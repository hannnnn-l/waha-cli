# waha-cli: read-only WAHA CLI

A read-only command-line client for the self-hosted WAHA (WhatsApp HTTP API, GOWS engine, 2026.8.2) at `~/Code/waha`. It reads messages, chats, contacts, groups, labels, session info and attachments. It can't send, mark anything as read, react, control sessions, change settings or delete. Python 3.10, standard library only.

## Guarantees

- **Read-only key only.** The key comes from `$WAHA_MCP_READONLY_KEY`, or else from the one `WAHA_MCP_READONLY_KEY=` line of `~/Code/waha/.env`. The CLI skips every other line of that file, never looks at the admin `WAHA_API_KEY`, sends the key only as the `X-Api-Key` header, and scrubs it from all output.
- **Client-side allowlist** (`waha_cli/allowlist.py`, printed by `waha-cli routes`). Only `GET` requests to the configured loopback origin get through, and only on the listed routes with validated path and query parameters. Everything else is refused before a socket opens. There's no proxy, and redirects are never followed. Excluded on purpose: pairing/QR, screenshot, session control, presence, profile pictures, live WhatsApp lookups, capping/timelock fetches, keys/apps/environment/debug, and the legacy `GET /api/sendText`.
- **Capability prefix redaction.** WAHA builds `media.url` as `WAHA_BASE_URL/api/files/...`, and in production that base URL is a secret. Before anything is printed, the CLI cuts everything up to and including `/api/files/`, so the URL becomes `files/<session>/<file>`. The prefix is detected from the URL itself, not read from `.env`. Session config secrets (proxy passwords, webhook URLs/HMAC keys/headers) and `mediaKey` are redacted too.
- **`downloadMedia` is always explicit.** Message requests always send `downloadMedia=false` unless you opt in with `--download-media`. See [Attachments](#attachments).
- **Pacing.** Requests run one at a time, at least 0.25 s apart. Any request that may make WAHA fetch from WhatsApp's CDN waits at least 2 s after the previous one and is never retried.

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

Global options: `--session NAME` (default `default`), `-H/--human` for human-readable output instead of JSON, `--raw` to keep WAHA's raw `_data` engine payload in message output (still redacted).

Environment variables: `WAHA_MCP_READONLY_KEY`, `WAHA_CLI_ENV_FILE`, `WAHA_CLI_BASE_URL` (loopback `http://host:port` only, default `http://127.0.0.1:3001`), `WAHA_CLI_SESSION`, `WAHA_CLI_MIN_INTERVAL`, `WAHA_CLI_TIMEOUT`.

## Commands

| Command | What it reads |
|---|---|
| `routes` | the allowlist (no key, no network) |
| `version` / `server-status` | server version / uptime |
| `sessions list [--all]` | sessions visible to the key |
| `sessions get [NAME]` | status, config (redacted), engine info |
| `me` | paired account, including cached capping and timelock state |
| `chats list [--limit --offset --sort-by conversationTimestamp\|id\|name --sort-order --no-merge]` | chats |
| `messages list CHAT_ID\|all [--limit --offset --sort-order --since T --until T --from-me\|--not-from-me --ack STATUS --no-merge --download-media [--media-types P,...] [--max-media-errors N]]` | messages in one chat or across all chats |
| `messages get MESSAGE_ID [--chat CHAT_ID] [--download-media [--media-types P,...]]` | one message |
| `contacts list [--limit --offset --sort-by id\|name --sort-order]` / `contacts get ID` | contacts from WAHA's store |
| `groups list [--limit --offset --sort-by id\|subject --sort-order --exclude-participants]` | groups |
| `groups count` / `groups get GROUP_ID` / `groups participants GROUP_ID` | group details |
| `labels list` / `labels for-chat CHAT_ID` / `labels chats LABEL_ID` | labels (WhatsApp Business) |
| `lids list [--limit --offset]` / `lids count` | stored `@lid` to phone-number mappings |
| `attachment MESSAGE_ID [--chat CHAT_ID] -o PATH\|DIR [--stored-only] [--force]` | saves one attachment |

`--since` / `--until` accept Unix seconds, an ISO date or datetime (naive values use local time; `Z` or an offset are also accepted), or a relative age: `90m`, `36h`, `7d`, `2w`. They map to `filter.timestamp.gte` / `filter.timestamp.lte`. Serialized message ids (`false_<chat>_<id>[_<participant>]`) carry their chat. Raw ids need `--chat`.

**Composing.** For example, messages from the last 3 days across all chats:

```bash
waha-cli messages list all --since 3d --limit 500 --offset 0
waha-cli messages list all --since 3d --limit 500 --offset 500   # next page, until a page comes back empty
```

WAHA applies `limit` first and then drops reactions, poll votes and protocol messages. A page can therefore hold fewer items than `--limit`, so always advance `--offset` by `--limit`, never by the number of items returned.

## Output and exit codes

JSON goes to stdout. Errors go to stderr as `{"error": {"message", "exitCode", ...}}`. Exit codes:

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

## Attachments

WAHA's default is to download every missing attachment from WhatsApp when `downloadMedia` is omitted (`WHATSAPP_DOWNLOAD_MEDIA=true`). With `downloadMedia=false`, `media.url` is `null` even if the file is stored.

- `attachment` first derives WAHA's stored file name, `<Info.ID>.<ext>`, where `ext` is the first extension mime-types 2.1.35 / mime-db 1.52.0 gives for the mimetype (`false` if unknown, `application/was` → `zip`, Lottie stickers → `webp`/`zip`). It then tries `GET /api/files/<session>/<file>`. If that returns 404 and `--stored-only` isn't set, it makes **one** request for that message with `downloadMedia=true`. If WAHA returns a URL, it fetches the file from the loopback origin. If WAHA reports `media.error` or no URL, the CLI exits 7 without retrying.
- `messages list ... --download-media` never sends `downloadMedia=true` on the listing itself, because WAHA would fetch all missing files in parallel. Instead the CLI:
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

The offline suite covers:
- refusal of non-allowlisted paths, other origins, non-GET methods and bad query params, before any transport call;
- an explicit `downloadMedia` on every message request, `true` only with the opt-in;
- pacing and stop rules;
- redaction of capability prefixes, secrets and the key;
- the stored-file-key derivation.

Two consistency tests also run when their source files exist: the allowlist against `/tmp/waha-openapi.json`, and the mime table against a mime-db 1.52.0 checkout.

## WAHA-internal behaviour worth knowing

- Chats and groups reads go through GOWS's group cache, which refreshes the joined-groups list from WhatsApp at most once per 24 h when it's stale.
- `/api/{session}/lids/{lid}` and `/lids/pn/{phone}` aren't allowlisted: they fall back to a live WhatsApp query for unknown ids. Use `lids list` (store only) instead.
- Live capping and timelock endpoints aren't allowlisted either. `me` and `sessions get` include the cached values.
