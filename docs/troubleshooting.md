# Troubleshooting

Find the symptom, then follow the link or the fix. Problems of the root bootstrap (`image-init`) at the start of the container, such as exit code 4, are described in
[Installation](getting-started/installation.md#directories-and-rights); its messages are in `docker compose logs`.

## The manager does not start

The manager logs one line that names the cause and exits.

| Log message | Cause | Fix |
| --- | --- | --- |
| `no session signing key: set DMS_MANAGER_SESSION_KEY or DMS_MANAGER_SESSION_KEY_FILE` | No session key in the environment and none in `manager/secrets`. | Run `docker compose up -d` so the root bootstrap generates it on a new installation, or set a key, see [Environment variables](configuration/environment.md#keys). On an existing installation restore `session-key` from your recovery copy. |
| `set only one of DMS_MANAGER_SESSION_KEY and DMS_MANAGER_SESSION_KEY_FILE` | Both forms of a key are set. The same message exists for the backup key. | Remove one. |
| `the session signing key must have at least 32 characters`, `... at least 10 distinct characters` | The key is too short or too uniform. | Use a longer, random key. |
| `no backup key: set DMS_MANAGER_BACKUP_KEY or DMS_MANAGER_BACKUP_KEY_FILE` | No backup key in the environment and none in `manager/secrets`. The manager never runs without one. | On a new installation run `docker compose up -d`; on an existing one restore `backup-key` from your recovery copy, or set a key, see [Environment variables](configuration/environment.md#keys). |
| `a key is base64 text of 32 bytes` | The backup key has the wrong format. | Generate a key with `python3 -c 'import base64,secrets; print(base64.b64encode(secrets.token_bytes(32)).decode())'`. |
| `DMS_MANAGER_TRUSTED_PROXIES requires IP addresses or CIDR networks` | The list contains a name, `*` or another invalid entry. | List addresses or networks only. |
| `DMS_MANAGER_RATE_LIMIT_<GROUP> must be <requests>/<seconds> ...` | Invalid limit. | See [Rate limiting](security/rate-limiting.md#change-a-limit). |
| `cannot write <path> as uid <n>: permission denied on <directory>` | The data directories are not writable for the manager user. | Run `docker compose up -d`: the root bootstrap hands the directories to the manager user. |
| `<path> cannot use the WAL journal mode (SQLite kept '<mode>')` | The database lies on a file system that cannot provide SQLite's write-ahead log, for example one without shared memory. | Put the database directory on a local disk. |

## Sign-in and requests

| Symptom | Cause | Fix |
| --- | --- | --- |
| HTTP 403 `csrf_failed` on sign-in or on every change, behind a proxy | The proxy is not trusted, so the manager sees `http` while the browser sends an `https` origin. | [Reverse proxy](configuration/reverse-proxy.md#origin-check-behind-tls) |
| HTTP 403 `csrf_failed`, message `the Origin header is missing` | A session cookie was sent without an `Origin` header, for example by a script. | Use an API key, see [API authentication](api/authentication.md). |
| HTTP 429 `rate_limited` | The limit of the endpoint group or the [budget of the route](security/rate-limiting.md#route-budgets) is reached, or the client table is full. | Wait for the seconds in `Retry-After`. A group limit can be raised: [Rate limiting](security/rate-limiting.md). |
| HTTP 429 for every user behind a proxy; log warning `... carries X-Forwarded-For or Forwarded, but the peer is not trusted` | The proxy is not in `DMS_MANAGER_TRUSTED_PROXIES`, so all users share its address and its budget. | [Reverse proxy](configuration/reverse-proxy.md#warning-about-an-unlisted-proxy) |
| HTTP 503 `Retry-After: 10` on `/ui/events`; log `event stream refused; open stream cap reached` | 200 live update streams are open. | Close browser tabs, or wait: [Rate limiting](security/rate-limiting.md#live-update-stream). |
| HTTP 429 `too many failed attempts; try again later` | Five failed sign-ins within 15 minutes. | Wait for the time in `Retry-After`. A private source address locks only the account. |
| HTTP 428 `password_change_required` | The account still has its initial password. | Change the password in the GUI, see [First steps](getting-started/first-steps.md#initial-administrator). |
| HTTP 401 with an API key | The key is invalid, expired or disabled. | Create a new key, see [API authentication](api/authentication.md#create-and-manage-keys). |
| HTTP 413 | The request body is larger than the limit (1 MiB by default). | Send less data, or raise `DMS_MANAGER_MAX_BODY_BYTES`. |

## Changes to DMS are locked

The version of DMS is not confirmed. The field `reason` in `GET /api/v1/system/status` and in the GUI names the cause.
See [DMS version](configuration/dms-version.md#without-a-confirmed-version).

## The mail server is not connected

A page that needs the mail server shows a notice instead of its data. The title and badge name the state, and the reason
says why.

| Title | Badge | Meaning |
| --- | --- | --- |
| Mail server not connected | Unavailable | DMS could not be read; the mail server is down or unreachable. |
| Mail server version not confirmed | Analyzing, then Unknown | The DMS version check is running, or it finished without a confirmed version. See [DMS version](configuration/dms-version.md#without-a-confirmed-version). |
| Mail server is being read | Analyzing | The first read of DMS has not finished, or the executor was busy before any state was read. The notice on the *System* page asks again every 5 seconds, up to 24 times, and disappears once the mail server is connected; reload the page after that. |
| No adapter for this mail server | Failed | No DMS adapter is active for this version. |

The notice links to the setup page while the setup is not finished, otherwise to the *Services* tab of the *System* page.
The *System* page shows the same state in *DMS version*, *Compatibility*, *Configuration writes* and *Service health*, and the *Services* tab shows the notice instead of its table.

While the mail server is not connected, nothing that goes to DMS can be staged: mailboxes, aliases, domains and DMS
settings, including Anti-Spam and Mail server settings. The GUI shows the message *The mail server is not connected or
its version is not confirmed, so nothing was staged*. The REST API answers HTTP 503 with the code `dms_not_connected`
and the reason. Settings the manager owns, such as users, API keys, backup and retention, stay usable.

Changes that are already staged are not discarded and not applied. *Changes* marks each such change set *Waiting for the
mail server* and disables *Review and apply* for it. When the mail server is connected again the mark ends by itself. Until then
choose per change set: *Check again* validates it against the mail server (usable only while connected), *Discard*
removes it. Both are recorded in the audit log; see [Blocked change sets](features/changes-and-drift.md#blocked-change-sets).

## Dashboard shows gaps or no data

| Symptom | Cause | Fix |
| --- | --- | --- |
| Gaps in mail traffic, or the *Logs* page shows that `mail.log` is not readable | The root bootstrap could not grant read access to `mailserver/logs`, for example on NFS or CIFS without ACL support (not tested; the grant is proven only for the filesystem and DMS 17.0.0 of the integration gate). Its log line `mail log access for the manager` in `docker compose logs` names the state. | [Dashboard metrics](features/dashboard-metrics.md#mail-log-access) |
| Spam statistics unavailable | The Rspamd controller password file is missing. | [Dashboard metrics](features/dashboard-metrics.md#rspamd-access) |
| Quota usage unavailable | The reason names the step that failed: `master account not provisioned`, `master account credential unreadable`, `imap unreachable`, `imap tls handshake or certificate verification failed` or `master login rejected`. | [Installation](getting-started/installation.md#quota-master-account) |

## Read the manager log

The manager logs at `WARNING` by default. Set `DMS_MANAGER_LOG_LEVEL=DEBUG` and restart the manager to see what it does
toward DMS and in the background; `INFO` shows only state changes. Each line reads
`<time> UTC | <LEVEL> | dms-manager | <message>`, with `key=value` details. The log lines described here carry no passwords,
tokens, session identifiers or configuration values; the traceback of an unexpected exception is logged as the library
produced it, so review a log before sharing it.

| Lines (DEBUG unless noted) | Meaning |
| --- | --- |
| `version probe ...`, `version lock ...` | One probe per protocol with its timings, and each change of the version lock. |
| `drift round ...`, `snapshot ...` | The background comparison with DMS: incomplete reads, the retry wait, the age of the snapshot the dashboard shows. |
| `event stream subscribed/unsubscribed subscribers=N` | A browser opened or left the live channel. |
| `event published type=dashboard.changed subscribers=N` | A change hint went to the open browsers. |
| `live watch ...`, `... loop start/stop` | The background loops started or stopped. |
| `change set status ...`, `apply lock acquired ...` (INFO) | A change set moved to a new status, or an apply started. |

A failing probe or read is logged at `DEBUG` first. Only when it fails again, three times in a row or within five
minutes of a recovery, it becomes one `WARNING` that names `repeated=N first_seen_ago=S`. While the problem persists, the
manager repeats that warning at most once per minute. When it ends, one `INFO` line reports
`recovered after N failures in Ss`.

```text
2026-12-04 16:20:20 UTC | DEBUG    | dms-manager | event stream subscribed subscribers=1
2026-12-04 16:20:25 UTC | DEBUG    | dms-manager | event published type=dashboard.changed subscribers=1
2026-12-04 16:21:05 UTC | WARNING  | dms-manager | version probe failed protocol=imap host=127.0.0.1 port=143 error=TimeoutError duration_ms=5003 repeated=3 first_seen_ago=12s
2026-12-04 16:21:40 UTC | INFO     | dms-manager | version probe ok protocol=imap host=127.0.0.1 port=143 recovered after 5 failures in 47s
```

## Stopping and restarting

The manager closes its database cleanly on shutdown: it folds the write-ahead log into the database file. Compose gives
the manager 30 seconds and DMS 1 minute to stop before Docker ends them.

If the final step fails, the manager logs `the final WAL checkpoint failed; the WAL file stays for the next start`.
Keep the file with the suffix `-wal` next to the database. The next start reads it.
