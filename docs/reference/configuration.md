# Configuration

Flipper works without any setting. Everything below is optional and comes from environment variables
or from a file named `.env` in the Flipper folder. Copy `.env.example` to begin with, and never
commit your own file. A setting that is blank counts as not set.

| Setting family | Role |
| --- | --- |
| `FLIPPER_*` storage settings | Where your records, files, and backups are; see below |
| `FLIPPER_*` web security settings | Sign-in, session, origin, and host settings; see below |
| `EBAY_DISCOVERY_*` | Search on eBay from the Deals page; see below |
| `EBAY_SELLER_*` | Reading your own listings and orders; see below |
| `HOME_*`, `MAX_RADIUS_MILES`, `MIN_*`, `GROQ_API_KEY`, `DISCORD_WEBHOOK_URL` | [Analysis of exported listings](../guides/analysis.md); see below |
| `EBAY_ENV`, `EBAY_OAUTH_TOKEN` | Refreshing the [part prices](../guides/analysis.md#part-prices) of that analysis |
| account-deletion variables | eBay compliance endpoint verification |

## Search on eBay

The search on the Deals page signs in as an application, independently of your seller account:

| Variable | Meaning |
| --- | --- |
| `EBAY_DISCOVERY_ENV` | `production` (default) or `sandbox` |
| `EBAY_DISCOVERY_CLIENT_ID` | Environment-specific application client ID |
| `EBAY_DISCOVERY_CLIENT_SECRET` | Environment-specific application secret |
| `EBAY_DISCOVERY_MARKETPLACE` | Marketplace header; defaults to `EBAY_US` |

Browse production access requires eBay approval. Never expose the secret or minted Application
token. See [eBay discovery](../guides/ebay-discovery.md).

## Your own eBay listings and orders

| Variable | Meaning |
| --- | --- |
| `EBAY_SELLER_ENV` | `production` (default) or `sandbox` |
| `EBAY_SELLER_CLIENT_ID`, `EBAY_SELLER_CLIENT_SECRET` | The keys of your application in that environment |
| `EBAY_SELLER_RUNAME` | The RuName of that application |

See [eBay seller integration](../guides/ebay.md) for how to connect.

## Analysis of exported listings

| Variable | Meaning | Unless you set it |
| --- | --- | --- |
| `HOME_LAT`, `HOME_LON` | Where you start from | Rochester, NY |
| `MAX_RADIUS_MILES` | Listings farther away are left out | 100 |
| `MIN_PROFIT` | The least estimated profit for an alert, in dollars | 100 |
| `MIN_DEAL_SCORE` | The least score for an alert | 55 |
| `DISCORD_WEBHOOK_URL` | Where alerts are sent | No alerts |
| `GROQ_API_KEY` | An AI service that reads titles and descriptions, too | Not used |

## Storage locations

Flipper writes authoritative data to one SQLite database and an attachment directory beside it.
Blank values are treated as unset. The web app and CLI resolve locations the same way:

| Variable | Meaning |
| --- | --- |
| `FLIPPER_DATA_DIR` | Optional absolute directory supplying storage defaults |
| `FLIPPER_INVENTORY_DB` | Explicit inventory database path |
| `FLIPPER_ATTACHMENT_ROOT` | Explicit attachment directory |
| `FLIPPER_BACKUP_DIR` | Optional absolute directory for backups made in the web app |
| `FLIPPER_CREDENTIAL_BACKEND` | `keyring` (default) or `file` for the seller refresh token |

Write a Windows path in `.env` as it is and without quotation marks, even if it has a space in it:
`FLIPPER_DATA_DIR=D:\My records\flipper`. Between double quotation marks, a backslash begins a
special character, and `\f` would no longer be the beginning of a folder name.

Precedence:

1. Inventory database: CLI `--database`, else `FLIPPER_INVENTORY_DB`, else
   `FLIPPER_DATA_DIR/flipper_inventory.db`, else `data/flipper_inventory.db`. With nothing
   configured the web app uses the repository's `data/` directory and the CLI uses `data/` in the
   working directory, exactly as before. A command that finds no database there creates an empty one
   and prints its full path.
2. Attachments: CLI `--attachment-root`, else `FLIPPER_ATTACHMENT_ROOT`, else an `attachments`
   directory beside the selected database.
3. Backups made on the **Your data** page (`/settings/data`): `FLIPPER_BACKUP_DIR`, else a `backups`
   directory beside the directory that holds the database, which is `backups/` in the repository
   with nothing configured. A directory inside the database directory or the attachment directory is
   refused, because a backup must never become part of what it copies. Choose one on another drive
   if you can: a backup on the same drive does not survive that drive. `python main.py backup
   create` ignores this setting and always needs `--output-dir`. A [demo](../guides/demo.md) ignores
   it too, and keeps its backups in its own folder.
4. Credentials: `keyring` uses the operating system credential store. `file` stores the seller
   refresh token in `FLIPPER_DATA_DIR/credentials/ebay-seller.json` and requires `FLIPPER_DATA_DIR`.

A future persistent-disk layout can therefore be selected with one setting:

```text
$FLIPPER_DATA_DIR/
    flipper_inventory.db
    attachments/
    credentials/ebay-seller.json   (only with FLIPPER_CREDENTIAL_BACKEND=file)
```

Invalid storage settings, such as a relative `FLIPPER_DATA_DIR` or `FLIPPER_BACKUP_DIR`, a path that
cannot exist, or an unknown credential backend, stop the web app at startup and make CLI storage
commands exit with an error. The error shows the path as it was read. Resolving settings never
creates, moves, or copies files. The CLI-only analyzer caches
(`data/flipper_seen.db` and `data/part_prices.db`) are disposable and are not affected by these
settings.

## Web security

| Variable | Meaning |
| --- | --- |
| `FLIPPER_WEB_SECURITY_MODE` | `local` (default), `lan` (set by `python main.py web lan`), or `hosted` |
| `FLIPPER_PASSWORD_HASH` | Encoded owner-password hash from `python main.py auth hash-password` |
| `FLIPPER_SESSION_SECRET` | Session-signing secret from `python main.py auth session-secret` |
| `FLIPPER_PUBLIC_ORIGIN` | Canonical `https://` origin; required in hosted mode, rejected otherwise |
| `FLIPPER_ALLOWED_HOSTS` | Optional extra comma-separated trusted host names |

With nothing set, the web app runs in local mode and serves only this computer, as before. Hosted
mode refuses to start unless the hash, secret, and public origin are all valid. Configuring only one
of the hash and the secret stops startup in local mode. LAN mode requires the hash and generates a
per-process secret when none is configured; see [Phone access](../guides/phone-access.md). These
values are never stored in SQLite or backups. See [Web security](../operations/web-security.md).

The production container defaults to `FLIPPER_WEB_SECURITY_MODE=hosted`,
`FLIPPER_DATA_DIR=/var/data/flipper`, and `FLIPPER_CREDENTIAL_BACKEND=file`, and refuses to start
unless the data directory is on a mounted volume. See [Hosted
deployment](../operations/deployment.md).

### File credential backend

The file backend is for a single-user server whose persistent disk is already protected. It stores
only the refresh token the keyring would hold, as plaintext JSON, because a key kept on the same
host would not add protection. On POSIX systems the file is created owner read/write (`0600`), a
missing credentials directory is created owner-only, the file is replaced atomically, and it is
refused if its permissions are broader. Malformed or unreadable files fail as an unavailable
credential store without revealing contents. Keep the file out of source control, backups shared
with others, and logs. Connect with `python main.py ebay connect` on the host that owns the file.

`.env.example` lists every name. The Settings page displays only safe
environment/configuration/connection booleans. Secrets, refresh tokens, authorization codes, buyer
data, deletion tokens, and raw payloads must never appear in pages, logs, docs, or commits.
