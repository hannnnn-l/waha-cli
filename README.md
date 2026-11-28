# waha-cli

[![tests](https://github.com/hannnnn-l/waha-cli/actions/workflows/tests.yml/badge.svg)](https://github.com/hannnnn-l/waha-cli/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)

**A command-line client for your self-hosted [WAHA](https://waha.devlike.pro/) (WhatsApp HTTP API) server.**

Read your WhatsApp chats, messages, contacts and groups, download attachments, and send messages, files and reactions from the terminal. Output is JSON, so it pipes straight into `jq`, scripts and AI agents.

```console
$ waha-cli -H messages list all --since 1d
2026-09-14 09:15  [Alice Example]  Alice Example  see you at 10
    id=false_90000000000002@lid_AAA0000000000001
2026-09-14 09:16  [Test Group]  me  [application/pdf "report.pdf" 2.0 KB http://localhost:3000/api/files/default/AAA0000000000006.pdf]
    id=true_120363000000000001@g.us_AAA0000000000006_90000000000001@lid

$ waha-cli messages send +61400000002 "On my way"
{
  "id": "true_61400000002@c.us_3EB0...",
  "chatId": "61400000002@c.us",
  "type": "text"
}
```

## Features

- **Read everything**: chats, messages (one chat or all of them), contacts, groups and participants, labels, sessions.
- **Readable names**: messages come with `chatName`, `fromName` and phone numbers resolved, instead of bare `@lid` ids.
- **Attachments**: save one file, or every attachment in a listing, with one flag.
- **Send safely**: text, images, videos, documents, quoted replies and reactions. Sends go only to chats that already exist unless you say otherwise, and a failed send is never retried.
- **Flexible time filters**: `--since 7d`, `--since 2026-09-01`, `--until 36h`.
- **Automatic paging**: `--all-pages` or any `--limit`, beyond WAHA's 1000-per-request cap.
- **Your key stays secret**: it lives in the OS keyring, is sent only to your server, and is scrubbed from all output.
- **Small**: pure Python 3.10+, one dependency (`keyring`).

## Install

```bash
uv tool install git+https://github.com/hannnnn-l/waha-cli
# or
pipx install git+https://github.com/hannnnn-l/waha-cli
```

You need a running WAHA server and an API key for it. waha-cli is developed and tested against WAHA 2026.8 and 2026.9 with the GOWS engine. Other engines may work but are untested.

## Quick start

```bash
# 1. Point it at your WAHA server (the first one becomes the default)
waha-cli server add home http://127.0.0.1:3000

# 2. Store your API key (hidden prompt; it's checked against the server first)
waha-cli auth login

# 3. Check the connection
waha-cli auth status

# 4. Go
waha-cli -H chats list
waha-cli -H messages list all --since 24h
```

Use a WAHA key scoped to `read` (plus `send` if you want to send) rather than the admin key. With a read-only key, sends get a clear 403 error.

## Usage

### Read

```bash
waha-cli chats list --limit 50                          # recent chats
waha-cli messages list 61400000002@c.us --since 7d      # one chat
waha-cli messages list all --since 24h --all-pages      # every chat
waha-cli messages list all --since 24h --not-from-me    # only what you received
waha-cli messages get false_90000000000002@lid_AAA0000000000001
waha-cli contacts list --all-pages
waha-cli groups list --exclude-participants
waha-cli groups participants 120363000000000001@g.us
```

Add `-H` before the command for human-readable output, or keep the default JSON for scripts:

```bash
waha-cli messages list all --since 1d | jq -r '.[] | "\(.chatName): \(.body)"'
```

### Send

```bash
waha-cli messages send 61400000002@c.us "see you at 10"
waha-cli messages send +61400000002 "here it is" --file ~/report.pdf
waha-cli messages send 61400000002@c.us "the original" --file photo.jpg --as-file
waha-cli messages send 61400000002@c.us "agreed" --reply-to false_90000000000002@lid_AAA0000000000001
printf 'line 1\nline 2\n' | waha-cli messages send 120363000000000001@g.us -
waha-cli messages react false_90000000000002@lid_AAA0000000000001 👍
```

- The target is a chat id (`@c.us`, `@lid`, `@g.us`) or a phone number.
- The chat must already exist in WAHA, so a mistyped number fails (exit 9) instead of messaging a stranger. Use `--new-chat` to start a conversation with someone new.
- JPEG/PNG go as images, MP4 as video, anything else as a document. `--as-file` sends images and videos as documents in original quality. Files can be up to about 37 MB.
- Sends are never retried. If the network fails mid-send, the error tells you to check with `messages list CHAT --from-me --since 10m` before trying again.

> WhatsApp bans numbers that send in bulk or message many strangers. waha-cli doesn't rate-limit you, so keep sending occasional and personal.

### Attachments

```bash
waha-cli messages list 120363000000000001@g.us --since 7d --save-media ./wa-files/
waha-cli attachment false_120363000000000001@g.us_AAA0000000000006_90000000000001@lid -o ./report.pdf
```

Every media message in the output carries `media.url`, `mimetype`, `filename` and `size`, or an `error` when WAHA couldn't fetch the file (old media often has expired on WhatsApp's CDN).

## Commands

| Command | Description |
|---|---|
| `server add \| list \| use \| remove` | Manage the WAHA servers you connect to |
| `auth login \| status \| logout` | Store, check or delete the API key for a server |
| `version`, `status` | WAHA server version and uptime |
| `sessions list \| get` | WAHA sessions and their (redacted) config |
| `me` | The paired WhatsApp account |
| `chats list` | Chats |
| `messages list CHAT_ID\|all` | Messages in one chat, or across all chats |
| `messages get MESSAGE_ID` | One message |
| `messages send CHAT_ID [TEXT]` | Send text, or a file with `--file` |
| `messages react MESSAGE_ID EMOJI` | React to a message (`''` removes it) |
| `contacts list \| get` | Contacts from WAHA's store |
| `groups list \| count \| get \| participants` | Groups and their members |
| `labels list \| for-chat \| chats` | WhatsApp Business labels |
| `lids list \| count` | `@lid` to phone-number mappings |
| `attachment MESSAGE_ID -o PATH` | Save one attachment |

Run `waha-cli <command> --help` for every option. Common ones:

- `--limit N`, `--offset N`, `--all-pages`: paging for any listing.
- `--since T`, `--until T`: Unix seconds, an ISO date or datetime, or an age such as `90m`, `36h`, `7d`, `2w`.
- `--from-me` / `--not-from-me`, `--ack STATUS`: message filters.
- Global, before the command: `--server NAME`, `--session NAME`, `-H` (human output), `--raw` (WAHA's payload unchanged, still redacted).

## Configuration

Servers are stored in `~/.config/waha-cli/config.json` (no secrets). API keys are stored in your OS keyring under the service `waha-cli`.

| Environment variable | Purpose |
|---|---|
| `WAHA_CLI_URL`, `WAHA_CLI_KEY` | Use a server and key without any config, e.g. in CI or cron |
| `WAHA_CLI_KEY` | Override the stored key for the selected server |
| `WAHA_CLI_SESSION` | WAHA session name (default `default`) |
| `WAHA_CLI_TIMEOUT` | Seconds per request (default 600; pages of old messages can be slow while WAHA fetches media) |
| `WAHA_CLI_CONFIG_DIR` | Use a different config directory |

### Servers without a desktop keyring

On SSH-only machines and containers the system keyring is often missing or locked, and commands fail with `keyring unavailable` (exit 6). Either use `WAHA_CLI_URL` and `WAHA_CLI_KEY`, or install a file-based keyring:

```bash
uv tool install git+https://github.com/hannnnn-l/waha-cli --with keyrings.alt
```

and select it in `~/.config/python_keyring/keyringrc.cfg`:

```ini
[backend]
default-keyring=keyrings.alt.file.PlaintextKeyring
```

The key is then stored base64-encoded but **not encrypted** in `~/.local/share/python_keyring/keyring_pass.cfg` (mode 0600), about as safe as a key in an `.env` file.

## Output and exit codes

Results are JSON on stdout. Errors are JSON on stderr (`{"error": {"message": ..., "exitCode": ...}}`), and progress notes are JSON lines on stderr, so stdout stays clean for piping.

| Code | Meaning |
|---|---|
| 0 | Success |
| 2 | Usage error (bad arguments, nothing to send, file too large) |
| 3 | Request refused (not for the configured server) |
| 4 | WAHA returned an HTTP error (403 on a send: the key lacks the `send` scope) |
| 5 | Network error (on a send, the message may still have gone out) |
| 6 | Config problem (no server, no key, keyring unavailable) |
| 7 | Attachment couldn't be fetched or saved |
| 8 | Local file error |
| 9 | Unknown chat, or the message isn't in the given chat |

## Security

- The API key is read from a hidden prompt or stdin, never from a command-line argument, so it doesn't end up in shell history or `ps`.
- It is sent only to the configured server's origin, never to another host, even one named in a message's media URL. Redirects are not followed and no proxy is used.
- The key, passwords in URLs, webhook secrets and media keys are redacted from all output, including errors.
- Nothing is cached on disk; name lookups live in memory for one run.
- Over plain `http://` to another machine the key crosses the network unencrypted. Use `https://` or a private network.

## Use with AI agents

[`skills/waha-cli/SKILL.md`](skills/waha-cli/SKILL.md) is an agent skill that teaches an agent (OpenClaw, Claude Code and others that read `SKILL.md`) how to read chats, save attachments and send only approved messages with waha-cli. Copy or link the folder into your agent's skills directory.

## Development

```bash
git clone https://github.com/hannnnn-l/waha-cli
cd waha-cli
uv run python -m unittest discover -s tests -t .            # offline test suite, no network
WAHA_CLI_LIVE=1 uv run python -m unittest tests.test_live    # optional read-only smoke test against your server
```

The offline suite runs against a synthetic WAHA store with made-up ids, names and numbers, and CI runs it on Python 3.10 to 3.13. The live test only reads, with small limits; it never sends.

How names are resolved, how paging stays consistent, the GOWS field mapping and the WAHA routes deliberately left out are described in [docs/reference.md](docs/reference.md).

## Contributing

Issues and pull requests are welcome. Please run the offline test suite before opening a PR, and add tests for new behaviour. New commands should keep to the existing rules: no route that acts on WhatsApp live or exposes server secrets (see [docs/reference.md](docs/reference.md#routes-left-out-on-purpose)).

## Disclaimer

waha-cli is an independent project. It is not affiliated with or endorsed by WhatsApp, Meta or the WAHA project. Use it only with your own account and in line with WhatsApp's terms.

## License

[MIT](LICENSE)
